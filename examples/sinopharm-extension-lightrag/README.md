# LightRAG 实体关系检索扩展

扩展以 LightRAG 为后端检索实体和关系，并返回可核查的证据。

## 安装

在仓库根目录安装示例，并按扩展的配置要求启用。

```bash
make extension-install SOURCE=./examples/sinopharm-extension-lightrag
```

## 使用

配置 LightRAG 服务和授权范围。先用少量已知实体验证检索，再检查引用对应的原始证据及空结果处理。
