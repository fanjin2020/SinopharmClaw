"""从标准输入校验合并后的 Compose JSON，只输出组件名，不记录配置或环境变量。"""

import json
import re
import sys


def verify(config):
    services = config.get("services", {})
    errors = []
    for key in ("gateway", "frontend", "nginx", "redis"):
        if key not in services:
            errors.append(key + " 缺少必要服务")
    for name, service in services.items():
        refs = [service.get("image", "")]
        env = service.get("environment", {})
        if name == "provisioner":
            refs.append(env.get("SANDBOX_IMAGE", ""))
        if any(not re.fullmatch(r"[^@\s]+@sha256:[a-f0-9]{64}", ref or "") for ref in refs):
            errors.append(name + " 缺少不可变镜像摘要")
        if service.get("build") or service.get("privileged") or any("docker.sock" in str(x) for x in service.get("volumes", [])):
            errors.append(name + " 禁止构建、特权容器或宿主套接字")
        if name in {"frontend", "gateway"}:
            account = str(service.get("user", "")).split(":", 1)[0]
            if not re.fullmatch("[1-9][0-9]*", account) or "ALL" not in (service.get("cap_drop") or []) or "no-new-privileges:true" not in (service.get("security_opt") or []):
                errors.append(name + " 需要非 root 数字账号、移除额外能力并禁止获取新权限")
        if name == "gateway":
            if str(env.get("GATEWAY_ENABLE_DOCS", "false")).lower() != "false" or env.get("DEER_FLOW_AUTH_DISABLED") == "1" or env.get("SC_ALLOW_DEV_TARGETS") == "1":
                errors.append("生产网关禁止开启接口文档、关闭认证或放宽目标检查")
            if env.get("SC_PAYROLL_DATASET", "simulated") not in {"simulated", "official"}:
                errors.append("薪酬数据来源标识无效")
            try:
                targets = json.loads(env.get("SC_DATA_TARGETS", ""))
                if (
                    env.get("SC_PRODUCTION") != "1"
                    or not isinstance(targets, dict)
                    or any(not isinstance(v, list) or not all(isinstance(t, str) and re.fullmatch(r"[^\s/]+:[0-9]{1,5}", t) and 0 < int(t.rsplit(":", 1)[-1]) <= 65535 for t in v) for v in targets.values())
                ):
                    raise ValueError
            except (ValueError, TypeError):
                errors.append("网关生产开关或数据连接目标配置错误")
    return errors


if __name__ == "__main__":
    problems = verify(json.load(sys.stdin))
    if problems:
        sys.exit("\n".join(problems))
    print("生产镜像与基础配置校验通过")
