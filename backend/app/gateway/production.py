"""生产网关在接收请求前核对运行边界。"""

import os


def validate_runtime(config) -> None:
    from app.gateway.data_sources.access import dataset_name
    from app.gateway.deps import _multi_process_signal
    from app.production_policy import production, violations
    from sinopharm.config.deployment_config import multi_instance_declaration

    dataset_name()
    multi = multi_instance_declaration(config) is not None
    if errors := violations(os.environ, multi_instance=multi):
        raise ValueError("、".join(errors))
    if not production(os.environ):
        return
    if multi:
        from app.gateway.auth.config import validate_shared_key

        validate_shared_key()
    provider = getattr(getattr(config, "sandbox", None), "use", "")
    if not provider or provider.rsplit(":", 1)[-1] == "LocalSandboxProvider":
        raise ValueError("生产环境必须配置隔离沙箱，禁止在网关宿主机执行任务")
    if _multi_process_signal(config) and not os.getenv("SINOPHARM_INTERNAL_AUTH_TOKEN", "").strip():
        raise ValueError("多进程网关必须显式配置共享的内部认证令牌")
