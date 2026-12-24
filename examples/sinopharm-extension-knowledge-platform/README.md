# 知识平台扩展

扩展在知识库管理接口上提供平台策略、目录发现和权限校验。

## 安装

在仓库根目录安装示例，并按扩展的配置要求启用。

```bash
make extension-install SOURCE=./examples/sinopharm-extension-knowledge-platform
```

## 使用

先安装 [知识库管理](../sinopharm-extension-knowledge-management/README.md)，再启用本扩展。用不同权限账号分别验证知识目录、文档目录和查询结果。

## 验证

从 `backend` 目录运行对应回归测试。

```bash
uv run pytest tests/test_knowledge_platform_extension.py -q
```
