# 知识库管理扩展

扩展提供知识库管理接口、文档处理状态和提供方适配。

## 安装

在仓库根目录安装示例，并按扩展的配置要求启用。

```bash
make extension-install SOURCE=./examples/sinopharm-extension-knowledge-management
```

## 使用

按扩展声明配置组织与知识范围。依次验证创建知识库、导入文档、查询处理状态以及授权用户访问。

## 验证

从 `backend` 目录运行对应回归测试。

```bash
uv run pytest tests/test_knowledge_management_extension.py -q
```

<a id="opt-in-live-regression"></a>

## 真实提供方回归

明确配置测试服务和授权范围后再开启真实回归。核对管理员和普通用户的可见记录及提供方返回。[验证说明](VALIDATION.md)
