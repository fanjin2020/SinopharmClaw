# Kubernetes 部署

此 Helm Chart 部署工作区前端和网关，可选用独立的沙箱供给服务。准备 Kubernetes、Helm、镜像仓库和所需存储。

从本目录的 `values.yaml` 核对镜像、持久化、入口、模型与沙箱配置。正式配置应把密钥交给 Kubernetes Secret 或已有的密钥管理系统，再通过配置项引用。多副本部署需要与实例拓扑匹配的共享应用数据库和运行时存储。

```bash
helm lint ./deploy/helm/sinopharm
helm template sinopharmclaw ./deploy/helm/sinopharm -f /path/to/values.yaml
helm upgrade --install sinopharmclaw ./deploy/helm/sinopharm -f /path/to/values.yaml
```

已有发布使用同一发布名和命名空间升级。环境变量改名前请先按[迁移步骤](../../../README.md#环境变量前缀迁移)核对现有 Secret、卷和回退配置。

安装后依次检查 Pod 就绪、认证回调、模型请求和沙箱创建回收。

## 多副本和凭据

网关默认运行一个副本。增加 `gateway.replicas` 前，确认 PostgreSQL 业务库及检查点、数据库运行事件、运行心跳、Redis 流桥和共享用户数据卷均可用。Chart 根据副本数设置 `SINOPHARM_MULTI_INSTANCE`。如果使用 HPA 或集群命令扩容，请提前设置 `gateway.multiInstance` 为真，以便启动检查按多实例执行。

所有副本共用会话签名密钥 `AUTH_JWT_SECRET` 和凭据加密密钥 `SINOPHARM_CREDENTIALS_KEY`。从单机迁入时，先通过受控的密钥管理渠道保留原 `.jwt_secret` 与 `.credentials_key` 对应的值。配置 `existingAppSecret` 时，核对该 Secret 同时包含前端和内部通信所需的密钥。丢失凭据加密密钥会使已存凭据无法解密。

内置沙箱供给服务和网关使用同一个 `PROVISIONER_API_KEY`。可以独立调整 `provisioner.replicas`。并发创建同一资源时，Kubernetes 可能返回 HTTP 409，服务按已有对象处理。多副本部署还应核对 PodDisruptionBudget，确保维护期间有可用副本。

## 覆盖配置时保留的字段

`config` 是整段 YAML 文本。请复制当前 `values.yaml` 中的完整配置再修改。下方仅摘录需要核对的字段，不能直接作为完整部署配置。记忆检索索引使用每个 Pod 独立的 `emptyDir`，避免多个副本同时写入共享盘上的 SQLite 索引。

```yaml
config: |
  config_version: 63
  sandbox:
    provisioner_api_key: $PROVISIONER_API_KEY
  memory:
    backend_config:
      retrieval_index_path: /var/lib/deerflow/memory-index
```
