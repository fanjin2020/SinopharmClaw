# 沙箱供给服务

供给服务负责创建和回收 Kubernetes 沙箱资源。网关通过该服务申请隔离执行环境，常见的健康检查入口是 `GET /health`。

启用前确认集群访问、命名空间、镜像和数据卷配置。部署后验证创建、命令执行、文件读写、释放和异常回收。Kubernetes 安装见[部署说明](../../deploy/helm/deer-flow/README.md)。
