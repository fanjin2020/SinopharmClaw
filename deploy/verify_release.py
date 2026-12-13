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
        if name == "gateway":
            try:
                targets = json.loads(env.get("SC_DATA_TARGETS", ""))
                if env.get("SC_PRODUCTION") != "1" or not isinstance(targets, dict) or any(not isinstance(v, list) or not all(isinstance(t, str) and re.fullmatch(r"[^\s/]+:[0-9]{1,5}", t) for t in v) for v in targets.values()):
                    raise ValueError
            except (ValueError, TypeError):
                errors.append("网关生产开关或数据连接目标配置错误")
    return errors


if __name__ == "__main__":
    problems = verify(json.load(sys.stdin))
    if problems:
        sys.exit("\n".join(problems))
    print("生产镜像与基础配置校验通过")
