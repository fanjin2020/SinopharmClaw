"""生产网关在接收请求前核对运行边界。"""

import os


def validate_runtime(config) -> None:
    from app.gateway.auth_disabled import is_auth_disabled_requested, is_explicit_production_environment
    from app.gateway.data_sources.payroll import dataset_name
    from app.gateway.deps import _multi_process_signal

    dataset_name()
    if not is_explicit_production_environment():
        return
    if is_auth_disabled_requested():
        raise ValueError("生产环境禁止关闭身份验证")
    provider = getattr(getattr(config, "sandbox", None), "use", "")
    if not provider or provider.rsplit(":", 1)[-1] == "LocalSandboxProvider":
        raise ValueError("生产环境必须配置隔离沙箱，禁止在网关宿主机执行任务")
    if _multi_process_signal(config) and not os.getenv("DEER_FLOW_INTERNAL_AUTH_TOKEN", "").strip():
        raise ValueError("多进程网关必须显式配置共享的内部认证令牌")
