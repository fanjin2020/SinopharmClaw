# Kubernetes 部署

此 Helm Chart 部署工作区前端和网关，可选用独立的沙箱供给服务。准备 Kubernetes、Helm、镜像仓库和所需存储。

从本目录的 `values.yaml` 核对镜像、持久化、入口、模型与沙箱配置。正式配置应把密钥交给 Kubernetes Secret 或已有的密钥管理系统，再通过配置项引用。多副本部署需要与实例拓扑匹配的共享应用数据库和运行时存储。

```bash
helm lint ./deploy/helm/deer-flow
helm template sinopharmclaw ./deploy/helm/deer-flow -f /path/to/values.yaml
helm upgrade --install sinopharmclaw ./deploy/helm/deer-flow -f /path/to/values.yaml
```

安装后依次检查 Pod 就绪、认证回调、模型请求和沙箱创建回收。
